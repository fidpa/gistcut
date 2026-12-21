# gistcut

[![CI](https://github.com/fidpa/gistcut/actions/workflows/ci.yml/badge.svg)](https://github.com/fidpa/gistcut/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python)](https://www.python.org/)
![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Linux-lightgrey)
[![Claude Code plugin](https://img.shields.io/badge/Claude%20Code-plugin-orange)](https://code.claude.com/docs/en/plugins/install)

Get the gist of a long recording, then watch only the parts you pick.

A one-hour talk, a meeting recording or a lecture is hard to skim. gistcut is a
plugin for Claude Code: Claude reads the whole transcript, writes a summary
with timestamps you can check, suggests the passages worth watching, and cuts
the ones you tick into one MP4. Clips start and end at sentence boundaries,
are joined with a short crossfade, and each becomes a chapter that names its
time in the original. For the first seconds of each clip, a caption shows the
same, and a subtitle track you can switch on carries what is said.

For social media it cuts a short as well: a few passages at their exact
times, in the order you choose, in portrait format with the spoken text
burned into the picture. An audio recording, such as a sermon or a podcast,
gets a still picture instead, for example the page where the whole recording
can be heard, and a line saying where that is.

```
in cut from 00:00 | original from 07:13 | The floor plan with the wrong square metres
in cut from 03:29 | original from 26:43 | How JBIG2 swaps characters
in cut from 07:42 | original from 34:56 | The call with Xerox, and RTFM
in cut from 12:00 | original from 44:13 | The bug in the factory setting too
in cut from 14:18 | original from 47:21 | Xerox reproduces an eight-year-old bug
in cut from 16:29 | original from 52:56 | Back to the birth certificate
```

That is the cut of a 64-minute conference talk (see [Example](#example)): six
passages, 18 minutes, one chapter each.

## Install

In Claude Code:

```
/plugin marketplace add fidpa/gistcut
/plugin install gistcut@gistcut
```

From a shell, the same is `claude plugin marketplace add fidpa/gistcut` and
`claude plugin install gistcut@gistcut`. To update, refresh the catalog with
`/plugin marketplace update gistcut`, then run
`claude plugin update gistcut@gistcut` and restart Claude Code.

Requirements:

- Python 3.10 or newer; the script uses the standard library only
- `ffmpeg` and `ffprobe` on your `PATH` (`brew install ffmpeg`,
  `apt install ffmpeg`)
- For recordings without subtitles only: `whisper-cli` from
  [whisper.cpp](https://github.com/ggml-org/whisper.cpp) (`brew install
  whisper-cpp`; on Linux, build it from source) and a ggml model such as
  `ggml-large-v3-turbo.bin` from the
  [whisper.cpp models](https://huggingface.co/ggerganov/whisper.cpp/tree/main).
  Point `GISTCUT_WHISPER_MODEL` at the file, or pass `--model`.
- For shorts only: an `ffmpeg` built with libass, which draws the subtitles
  into the picture. The `ffmpeg` of Debian, Ubuntu and Fedora has it; the one
  from Homebrew does not. On macOS, `brew install ffmpeg-full` installs one
  next to it without replacing it; point `GISTCUT_FFMPEG` at
  `/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg`. `GISTCUT_FFPROBE` and
  `GISTCUT_WHISPER_CLI` choose the other programs the same way.

## Use

```
/gistcut ~/Videos/talk.mp4
/gistcut ~/Videos/talk.mp4 only the part about the budget
```

If another plugin already uses the name, the skill is `/gistcut:gistcut`.

1. The script lists the audio tracks of the recording and the subtitle files
   next to it (`talk.vtt`, `talk.en.srt`, or a transcript in JSON from
   openai-whisper or faster-whisper, `talk.json`). If there are several of
   either, Claude asks which one to use. Without subtitles it asks for the
   spoken language and transcribes with whisper.cpp.
2. The script condenses the subtitles to one line per minute, and Claude reads
   all of it, not just the beginning and the end.
3. The summary goes to `talk.gist.md` next to the video, with a timestamp for
   every topic. A short version appears in the chat.
4. Claude suggests highlights with their length and why each is worth
   watching, within a total length if you name one, and you tick the ones you
   want.
5. The picked passages go into the summary as a list the script reads. The
   script cuts them into `talk-gistcut.mp4`, or into one file per passage if
   you ask for that, and the summary gets a column with the time of each
   passage in the cut. To change the cut later, edit the list and ask again.

Claude writes the summary and the chapter titles in the language you write in,
whatever the language of the recording. An audio file gets a summary and no
cut, but it can get a short over a still picture.

For a short, ask for one, with a length if 60 seconds is not what you want:

```
/gistcut ~/Videos/talk.mp4 a 60-second short that makes people want to watch the talk
```

Claude lists the sentences with their exact times, picks passages that open
with the strongest line, and looks at a picture of the video to choose what
goes into the portrait frame: the speaker, both tiles of a video call, or the
whole picture. It shows you the passages and a preview picture of the layout
before the short is cut into `talk-short.mp4`.

For an audio file, give Claude a picture to show, or let it take a screenshot
of the page where the whole recording is published, if it has a browser tool.
That page is what a viewer finds after tapping the link in the post, so the
short shows them where they are going. A footer line below the subtitles can
say the same in words.

## Example

David Kriesel's talk "Traue keinem Scan, den du nicht selbst gefälscht hast"
(31C3, 2014, in German, 64 minutes) is about Xerox scanners that changed digits
while scanning. The recording and German and English subtitles are on
[media.ccc.de](https://media.ccc.de/v/31c3_-_6558_-_de_-_saal_g_-_201412282300_-_traue_keinem_scan_den_du_nicht_selbst_gefalscht_hast_-_david_kriesel).
The metadata of the video file give the license as
[CC BY 3.0 DE](https://creativecommons.org/licenses/by/3.0/de/), which allows
cutting it as long as you credit the author and say that you edited it.

With the SD file (`h264-sd`, 576p, 241 MB) and the German subtitles in one
folder:

```
/gistcut ~/Videos/kriesel/31c3-6558-de-en-Traue_keinem_Scan_den_du_nicht_selbst_gefaelscht_hast_sd.mp4
```

The file has two audio tracks, the talk and an English interpretation, so
Claude asks which one to use; the talk is track 0. Measured on an Apple M4
Pro with the subtitles from media.ccc.de:

| Step | Result | Time |
|---|---|---|
| `transcript` | 62 lines, 10,348 words | under 1 s |
| summary and highlights | `.gist.md` with 10 topics, 6 highlights | depends on the model |
| `cut` | the six passages above, 18:24 | 11 s |

Without the subtitles, `transcribe --language de` with `ggml-large-v3-turbo`
took 3 minutes 30 seconds for the whole talk and found 10,171 words. Cut along
those word times, the six passages started at most 4 seconds away from the
run with subtitles.

## The script on its own

The skill calls one script, `skills/gistcut/scripts/gistcut.py`. It runs
without Claude as well; then you pick the clips yourself.

```
usage: gistcut.py inspect [-h] media

positional arguments:
  media       video or audio file

options:
  -h, --help  show this help message and exit
```

```
usage: gistcut.py transcript [-h] [--block SECONDS] [--save] [--sentences]
                             subs

positional arguments:
  subs             subtitles, .vtt, .srt or whisper .json

options:
  -h, --help       show this help message and exit
  --block SECONDS  seconds per line (default 60)
  --save           write to the cache folder and print the path
  --sentences      one line per sentence with its start and end in seconds
                   instead, for a short
```

```
usage: gistcut.py transcribe [-h] --language LANG [--model FILE]
                             [--audio-track N] [--out FILE] [--force]
                             media

positional arguments:
  media            video or audio file

options:
  -h, --help       show this help message and exit
  --language LANG  spoken language, such as en or de
  --model FILE     ggml model file (default: $GISTCUT_WHISPER_MODEL)
  --audio-track N  audio stream, from 0 (default 0)
  --out FILE       output .vtt (default: next to the media file)
  --force          replace an existing output file
```

```
usage: gistcut.py cut [-h] --subs FILE [--clip FROM TO TITLE] [--clips FILE]
                      --out FILE [--split] [--audio-track N]
                      [--from-label WORD] [--no-captions] [--no-subtitles]
                      [--language LANG] [--dry-run] [--force]
                      video

positional arguments:
  video                 video file

options:
  -h, --help            show this help message and exit
  --subs FILE           subtitles of the video, .vtt, .srt or whisper .json
  --clip FROM TO TITLE  times as seconds or h:mm:ss, and a title; repeatable
  --clips FILE          clips from a file, one per line as FROM TO TITLE; in a
                        .md file only the lines in gistcut code blocks
  --out FILE            output .mp4
  --split               one MP4 per clip instead, named after --out with -01,
                        -02 and so on
  --audio-track N       audio stream, from 0 (default 0)
  --from-label WORD     word before the original time in chapter titles
                        (default "from")
  --no-captions         leave out the caption track that names each clip
  --no-subtitles        leave out the subtitle track with what is said in the
                        cut
  --language LANG       language of the subtitles, such as en or de (default:
                        as named in the subtitle file or its name)
  --dry-run             snap and list the chapters only
  --force               replace an existing output file
```

Exit codes: 0 success, 1 the run failed (nothing is written), 2 invalid input
or a missing program, 130 interrupted. The model file for `--model` ends in
`.bin`; a clip shorter than 2 seconds after snapping is invalid input, in a
short one shorter than 0.5 seconds.

`cut` needs at least one clip, from `--clip`, `--clips` or both. A clips file
has one clip per line: two times and the rest of the line as the title,
separated by spaces or tabs. Lines starting with `#` are skipped, and brackets
around a time are fine. In a Markdown file only the lines inside a code block
marked `gistcut` count, which is how the skill keeps the picked passages in
the summary:

````
```gistcut
[07:13] [09:40] The floor plan with the wrong square metres
1603 1859 How JBIG2 swaps characters
```
````

Edit the block and run `cut` again to change a cut.

`transcript`, `cut` and `short` read a whisper transcript in JSON wherever
they take subtitles: `segments` with `words`, each with `word`, `start` and
`end`, as openai-whisper writes it with `--word_timestamps True`; the segments
of faster-whisper, saved as JSON, have the same fields. It counts as subtitles
with one word per cue. Without word times the segments are used as cues, and
the script warns. `inspect` lists a `.json` file only if it holds such a
transcript.

```
usage: gistcut.py frame [-h] --at TIME video

positional arguments:
  video       video file

options:
  -h, --help  show this help message and exit
  --at TIME   time as seconds or h:mm:ss
```

```
usage: gistcut.py short [-h] --subs FILE [--clip FROM TO TITLE] [--clips FILE]
                        [--corrections FILE] --out FILE [--region X Y W H]
                        [--image FILE] [--top Y] [--label TEXT] [--title TEXT]
                        [--tagline TEXT] [--accent RRGGBB] [--footer TEXT]
                        [--background RRGGBB] [--font NAME] [--audio-track N]
                        [--preview] [--dry-run] [--force]
                        media

positional arguments:
  media                 video file, or an audio file with --image

options:
  -h, --help            show this help message and exit
  --subs FILE           subtitles of the recording, .vtt, .srt or whisper
                        .json
  --clip FROM TO TITLE  times as seconds or h:mm:ss, and a title; repeatable;
                        the short keeps this order
  --clips FILE          clips from a file, one per line as FROM TO TITLE; in a
                        .md file only the lines in gistcut-short code blocks
  --corrections FILE    misheard words to replace in the subtitles, one per
                        line as TIME WRONG -> RIGHT; in a .md file only the
                        lines in gistcut-corrections code blocks
  --out FILE            output .mp4
  --region X Y W H      part of the picture in pixels; repeatable, stacked top
                        to bottom (default: the whole picture)
  --image FILE          still picture (.png, .jpg, .webp) shown instead of the
                        recording's; needed for an audio file
  --top Y               where the picture starts, in pixels from the top of
                        the frame (default: below the title, or centred)
  --label TEXT          name shown on a region, one per --region
  --title TEXT          line above the picture
  --tagline TEXT        smaller line below the title
  --accent RRGGBB       colour of the tagline and the footer (default CCCCCC)
  --footer TEXT         line below the subtitles for the whole short, such as
                        where the full recording is
  --background RRGGBB   colour around the picture (default 111111)
  --font NAME           font family of all text (default Arial); warns if it
                        is not installed
  --audio-track N       audio stream, from 0 (default 0)
  --preview             write one picture of the layout to the cache folder
                        instead, and print its path
  --dry-run             list the clips only, and the words in them that
                        whisper was unsure about if --subs is a .json with
                        probabilities
  --force               replace an existing output file
```

A short starts where a clip starts, so the times have to be exact.
`transcript --sentences` lists every sentence with its start and end, and marks
where each part after a comma begins:

```
[01:16] 76.46-104.60 I think, @77.44 that most of us agree, @80.76 the aim is not ...
```

A misheard word would be burned into the picture. `--corrections` replaces it
there and leaves the transcript as it is. The file has one correction per line,
the time in the recording, what the transcript says, an arrow and what should
be shown; in a Markdown file the lines go into a block marked
`gistcut-corrections`:

````
```gistcut-corrections
76.5 pair ish -> parish
[21:07] Jon -> John
```
````

The time may be up to 5 seconds off; the closest place counts. Upper and lower
case have to match, punctuation around the words may be left out and then
stays. A correction that fits nowhere ends the run with exit code 2 and names
the closest place where the words are said, so none is dropped unnoticed.

With a transcript in JSON that carries probabilities, `short --dry-run` lists
the words in the chosen clips that whisper gave less than 0.5, except those
already corrected. The original time can be copied into a correction:

```
unsure in short at 12.3 s | original 88.75 | pair | probability 0.31
```

`frame` saves one picture of the video to the cache folder and prints where its
content lies, for instance the tiles of a video call between black bars:

```
picture: 1920x1080
content rows: 263-816
content columns in rows 263-816: 0-1920
```

Two tiles side by side are one column band; split it where the picture shows
the border. A short of both tiles, with a name on each:

```
gistcut.py short call.mp4 --subs call.vtt --clips call.gist.md --out call-short.mp4 \
  --region 962 266 956 546 --region 2 266 956 546 \
  --label "First speaker" --label "Second speaker" --title "The title"
```

A short of a sermon on audio, over the top 1106 pixels of a screenshot of its
page (1080x1920), with the grey of that page around it:

```
gistcut.py short sermon.mp3 --subs sermon.vtt --clips sermon.gist.md --out sermon-short.mp4 \
  --image page.png --region 0 0 1080 1106 --top 0 --background 27272A \
  --accent CF733C --footer "The whole sermon on example.org"
```

## How a cut is made

- **Snapping.** A clip starts at the last sentence start at or before `FROM`
  and ends at the first sentence end at or after `TO`, each moved outward by up
  to 1 second. A `FROM` in whole seconds also means a sentence that starts
  within that second, because the transcript rounds its times down. Sentence
  boundaries come from the subtitles: a word ending in `.`, `?` or `!`, except
  abbreviations such as "e.g." or "z.B.", "etc." and single letters before a
  word in lower case, and German ordinals ("am 1. August", "im 19.
  Jahrhundert"). If there is no boundary within 60 seconds, the time stays as
  given and the script warns.
- **Silent neighbours.** With one word per cue, as `transcribe` writes them,
  the pause between two sentences is known. The clip then keeps that pause, at
  least 0.5 seconds for the crossfade and at most 1 second. If a word of the
  sentence before or after is spoken in that stretch, the picture runs on and
  the sound is switched off. With other subtitles the clip is 1 second longer
  on both sides, and you may hear a neighbouring word there.
- **Merging.** Clips that overlap after snapping become one clip with both
  titles.
- **One ffmpeg run.** The script seeks into the video once per clip, brings
  each clip to a constant frame rate and an even frame size, joins the clips
  with a 0.5 second crossfade (`xfade` and `acrossfade`), and encodes H.264
  (CRF 22, yuv420p) with AAC at 128 kbit/s, 48 kHz, at the source resolution.
  Only the chosen clips are encoded, which is why the cut above took seconds.
- **Chapters.** One per clip, titled "Title (from 07:13)" with the time in the
  original, as h:mm:ss from one hour on.
- **Captions.** A subtitle track (`mov_text`) names each clip for its first
  5 seconds, after the crossfade, with its start and end in the original and
  its title: `07:13`, an en dash, `09:40 · Title`. If that is longer than 42
  characters, the title goes on a second line; nothing is shortened. The track is marked as default and as forced,
  so players that read these marks show it without being asked. ffmpeg cannot
  write the forced mark that Apple's players read, so the script sets it in
  the finished file. Markup in a title, such as `<b>`, is shown as written.
  `--no-captions` leaves the track out.
- **Subtitles.** A second subtitle track carries what is said in the cut: the
  cues of `--subs`, moved to their place in the cut and kept to their clip, up
  to the crossfade into the next one. Word-by-word cues, as whisper.cpp and
  rolling captions have them, are joined into lines of up to 42 characters,
  two lines at most, ending with a sentence or a pause of more than 1 second.
  The track is off until you switch it on. Players show one subtitle track at
  a time, so this one repeats the caption above the spoken line while a
  caption shows. The track names its language, so that menus can list it: from
  `--language`, from the line `Language:` at the top of a `.vtt` file, which
  `transcribe` writes, or from a file name such as `talk.de.srt`.
  `--no-subtitles` leaves the track out.
- **One file per clip.** With `--split`, every clip becomes a file of its own,
  `talk-gistcut-01.mp4` for `--out talk-gistcut.mp4` and so on, without
  crossfades and chapters, with the chapter title as the file's title and the
  same caption and subtitles. Each clip is encoded in its own ffmpeg run, and
  no file is written before all are checked.
- **Checked before it is placed.** ffprobe has to find one video and one audio
  stream of the expected length and one chapter per clip. The chapter track
  that Apple's players read has to be there as well, and so does the caption
  track: marked as forced, with one caption at the start of each clip. The
  subtitle track must not be marked as forced and has to hold every cue at its
  planned time. Otherwise the run ends with exit code 1 and the output file is
  not written. What the script writes where is listed in
  [SECURITY.md](SECURITY.md).

## How a short is made

- **Exact times, your order.** Clips start and end where you say, without
  snapping and without merging, and follow each other in the order given,
  so the short can open with its strongest line. They are joined with hard
  cuts; the sound fades in and out over 0.04 seconds at each cut, so it does
  not click.
- **Portrait frame.** 1080x1920. Each `--region` is scaled to the full width
  and stacked below the one before; without `--region` the whole picture is
  used. With a title, the stack starts below it at y 420;
  a stack too tall for that is centred, with the title on the picture, and a
  stack taller than the frame is scaled down. `--top` sets where the stack
  starts instead, and `--background` the colour around it.
- **A still picture for audio.** With `--image`, the regions come from that
  picture instead of the recording's, and it stays the same for the whole
  short, at 25 frames per second. That is the only way to make a short of an
  audio file; the cover image an MP3 may carry is not used.
- **Burned-in subtitles.** What is said appears in pieces of up to 26
  characters, broken after a sentence, after a comma, and before a pause of
  more than 1 second, in white with a black outline. With two or more regions
  they sit on the seam between the first two, where they cover no face; with
  one region below the picture, at most at two thirds of the height, because
  the platforms lay their own buttons and text over the bottom. Every clip's
  first piece starts with a capital letter. Title, tagline and labels are
  drawn by libass as well; text that would be markup there, such as `{`, is
  shown as written.
- **Fonts.** All text is drawn in `--font`, Arial by default. Where a font is
  missing, libass takes another one without an error. The script therefore
  draws one small picture first, reads from the log of libass which font it
  took, and warns if that is not the one you named. A font much wider than
  Arial can break a piece of the subtitles into two lines.
- **A footer.** `--footer` puts one line in the accent colour below the
  subtitles for the whole short, 200 pixels lower, or below the picture when
  the subtitles sit on a seam, at most at y 1660.
- **Sound.** Normalized to -14 LUFS, the level most platforms play speech at,
  AAC at 160 kbit/s. H.264 at CRF 20.
- **Checked before it is placed.** ffprobe has to find one H.264 picture of
  1080x1920 and one audio stream, both of the planned length. Otherwise the
  run ends with exit code 1 and the output file is not written.
- **A preview first.** `--preview` writes one picture of the layout, with
  title, labels and the first subtitle, to the cache folder, so the regions
  can be checked before the short is cut.

## What gistcut is not

- **Not a downloader.** It works on files you already have. Where a recording
  comes from, and whether you may cut and share it, is up to you.
- **Not tested on Windows.** CI runs on Ubuntu and macOS.
- **Not a video editor.** It cuts, crossfades, adds chapters, captions and
  subtitles and re-encodes with the settings above, keeping one audio track.
  In a cut nothing is drawn into the picture; captions and subtitles are
  separate tracks. A short is the one place where text goes into the
  picture, in a fixed layout: regions stacked, title, labels, subtitles and a
  footer. You choose the font and two colours; there are no templates, no
  music, no waveform, no zoom or tracking of a face.

Known limits:

- Subtitles written by hand and SRT files carry one time per cue, not per word.
  A sentence that starts in the middle of a cue then starts at the cue, and a
  sentence that ends in the middle of a cue ends with the cue. A clip can
  therefore begin with the last words of the sentence before and end with the
  first words of the sentence after; it does not stop inside a sentence.
- Subtitles without punctuation give no sentence boundaries; clips then start
  and end where you asked, and the script warns.
- A number of one or two digits followed by a period is read as an ordinal
  when a lower-case word, a month or one of about 40 German nouns follows ("am
  19. wieder", "im 19. Jahrhundert"), otherwise as the end of a sentence.
- Silent neighbours rely on the word times of whisper.cpp. In two German
  recordings they were off by 0.1 to 0.2 seconds, so a trace of a neighbouring
  word can remain where there is no pause between the sentences.
- Every clip holds its own decoder in memory during the cut. From a 4K source,
  8 clips took 11 GB; prefer fewer, longer passages there, or `--split`, which
  encodes one clip at a time.
- QuickTime and IINA show the chapters. The Files app and Quick Look on iPhone
  and iPad are untested, which is why the summary lists the time of each
  passage in the cut.
- QuickTime on the Mac shows the captions without being asked, and so does
  AVFoundation, the framework below QuickTime and Quick Look. VLC reads the
  same forced mark. Players that ignore it, and players set to never show
  subtitles, show the captions only when you switch them on. Whether a player
  lets you switch them off depends on the player; for a cut without them, use
  `--no-captions`.
- In AVFoundation the subtitle track is off by default; switched on, it
  replaces the caption track, which is why it repeats the captions. The
  caption track has no language tag, because your titles may be in another
  language than the recording; menus list it as an unknown language.
- Arial, the default font of a short, is missing on most Linux systems. On
  Debian 12 the text was drawn in DejaVu Sans, or in Liberation Sans with the
  package `fonts-liberation`; the script warns, and `--font "Liberation Sans"`
  names the font you have. A short has not been uploaded to a
  platform in testing; the subtitles stay out of the bottom third,
  where the platforms put their own buttons and text.
- The subtitles of a short are only as good as the transcript: a misheard
  word is burned into the picture unless you correct it. A high probability
  is no proof that whisper heard a word right, so read the sentence list
  before you pick.

Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

MIT, see [LICENSE](LICENSE). The example talk is David Kriesel's, under
CC BY 3.0 DE; this repository contains no part of it.
