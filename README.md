# CutOnBeat

**Plan short-video edits on the beat. Render them with FFmpeg.**

CutOnBeat is a small, dependency-light toolkit for automated short-video
editing. It splits the job into two layers that most auto-editing tools
tangle together:

- **Planning** (`cutonbeat/edit_planner.py`) decides *where* to cut. It
  analyses music beats, video scene cuts, and speech timestamps, then
  emits a plain-JSON **edit plan**.
- **Rendering** (`cutonbeat/renderer.py`) decides *how* to cut. It executes
  an edit plan with FFmpeg — trims, normalisation, transitions, music,
  voiceover, subtitles — and runs a numeric QC pass on the result.

Because the plan is just JSON, the same edit can be re-rendered with a
different template, handed to another renderer (Remotion, a desktop
editor, an MCP-driven tool), or reviewed by a human before a single
frame is rendered.

The one design rule that matters most: **segment boundaries snap to the
nearest music beat.** Cuts that land mid-bar are the main reason raw
FFmpeg splices look cheap; cuts on the rhythm look intentional.

## Features

- **Beat detection** — librosa when available, with a documented
  numpy autocorrelation fallback (40–200 BPM) so the planner runs
  anywhere FFmpeg + numpy exist.
- **Scene detection** — FFmpeg scene-score cuts, threshold tuned for
  similar scenes with soft joins (where the textbook 0.4 misses half
  the cuts).
- **Transcription** — optional faster-whisper integration with
  word-level timestamps for subtitle timing.
- **Edit-plan builder** — splits a target duration across clips,
  redistributes leftover time when a clip is too short, snaps internal
  boundaries to beats within a tolerance, never extends a segment past
  its source material.
- **Plan renderer** — validates the plan before rendering anything
  (timeline gaps, source lengths, missing files), executes cut/crossfade
  transitions that keep boundaries on the beat, falls back to a hard cut
  with a reported note when a source has no spare material for a
  crossfade, burns subtitle slots, and sidechain-ducks the music under
  voiceover slots so narration stays intelligible without hand-mixing.
- **Blur-band guard** — refuses blur bands that cover too much of the
  frame or slice through the subject zone, instead of silently
  producing a clear-soft-clear sandwich. Feathered edges when blur is
  legitimate.
- **Smooth Ken Burns** — 4× supersampling before `zoompan`, so pans move
  every frame instead of stepping.
- **Frame-diff QC** — median per-frame difference + frozen-frame ratio,
  sampled at 12 fps so frame-rate conversion doesn't false-alarm.

## Requirements

- Python 3.10+
- `ffmpeg` and `ffprobe` on PATH
- `numpy` (see `requirements.txt`)
- Optional: `librosa` (better beat tracking), `faster-whisper`
  (transcription)

## Quick start

```bash
pip install -r requirements.txt

# End-to-end demo with synthetic media (no input files needed):
python3 examples/make_demo.py
# -> demo-output/plan.json + demo-output/demo.mp4 + QC report
```

## Usage

Analyse media:

```bash
python3 -m cutonbeat.edit_planner beats music.mp3
python3 -m cutonbeat.edit_planner scenes clip.mp4 --threshold 0.3
python3 -m cutonbeat.edit_planner transcribe voice.mp3 --model tiny
```

Build an edit plan:

```bash
python3 -m cutonbeat.edit_planner plan \
  --target 45 --music track.mp3 \
  --clip opening.mp4 --clip middle.mp4 --clip ending.mp4 \
  --transition crossfade --out plan.json
```

Render a plan (see `examples/sample-edit-plan.json` for the schema):

```bash
python3 -m cutonbeat.renderer render-plan plan.json out.mp4
python3 -m cutonbeat.renderer render-plan plan.json out.mp4 \
  --width 720 --height 1280 --fps 30
```

Standalone helpers:

```bash
python3 -m cutonbeat.renderer kenburns photo.jpg clip.mp4 --seconds 6
python3 -m cutonbeat.renderer blur in.mp4 out.mp4 --band 1500-1650
python3 -m cutonbeat.renderer qc out.mp4
```

Or use it as a library:

```python
from cutonbeat.edit_planner import build_edit_plan
from cutonbeat.renderer import render_plan

plan = build_edit_plan(
    45.0,
    [{"source": "opening.mp4", "label": "opening"},
     {"source": "middle.mp4", "in": 2.0},
     {"source": "ending.mp4"}],
    music_path="track.mp3",
    transition="crossfade",
    subtitles=[{"start": 1.2, "end": 3.4, "text": "Title"}],
    voiceover=[{"start": 5.0, "source": "narration-line1.mp3"}],
)
```

## Edit-plan schema (v1)

```json
{
  "plan_version": 1,
  "target_duration": 45.0,
  "music": {"source": "track.mp3", "bpm": 112.3, "beats": [0.51, 1.05]},
  "segments": [
    {"index": 0, "source": "clip-a.mp4", "label": "opening",
     "source_in": 0.0, "source_out": 6.02,
     "timeline_start": 0.0, "timeline_end": 6.02,
     "snapped_to_beat": 6.02}
  ],
  "transitions": [{"at": 6.02, "type": "crossfade", "duration": 0.3}],
  "subtitle_slots": [{"start": 1.2, "end": 3.4, "text": "..."}],
  "voiceover_slots": [{"start": 5.0, "source": "line1.mp3"}]
}
```

Segments are contiguous on the timeline; music is assumed to start at
timeline 0. The renderer refuses plans that violate these invariants
instead of rendering something silently wrong.

## Architecture

```
clips + music ──► edit_planner ──► plan.json ──► renderer ──► out.mp4
                     │                              │
              beats / scenes /               validation, transitions,
              transcription                  ducking, subtitles, QC
```

Planning and rendering stay separate so shot *selection* (a human, or a
multimodal model) can sit above the planner, and richer renderers can
sit below the plan, without either side re-deciding the edit.

## Tests

```bash
python3 -m unittest discover -s tests
```

Planner tests need no media files and no FFmpeg — clips carry explicit
durations. See [CHANGELOG.md](CHANGELOG.md) for release notes and
[CONTRIBUTING.md](CONTRIBUTING.md) to get involved.

## Roadmap

- [ ] Shot scoring: rank candidate in/out points by motion and sharpness
- [ ] Loudness normalisation (LUFS) for the music bed
- [ ] Title-card slots in the plan schema
- [ ] Remotion template renderer consuming the same plan JSON
- [x] Planner unit tests (`tests/`, standard library only)
- [ ] Tests with synthetic media fixtures for the renderer

## License

MIT — see [LICENSE](LICENSE).
