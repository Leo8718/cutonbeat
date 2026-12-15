# Contributing to CutOnBeat

Thanks for looking. CutOnBeat is small on purpose: a planner that
decides *where* to cut and emits a JSON edit plan, and a renderer that
decides *how* to cut and executes the plan with FFmpeg. Contributions
that keep that split clean are the most welcome.

## Good first contributions

- **Bug reports with a plan attached.** If a render looks wrong, open an
  issue with the `plan.json` that produced it (paths can be renamed).
  The plan is plain JSON, so most bugs reproduce without your media.
- **Planner edge cases.** Beat snapping, short clips, redistribution —
  a failing unit test in `tests/` is the fastest way to get a fix merged.
- **Roadmap items** (see the README): shot scoring, LUFS loudness
  normalisation for the music bed, title-card slots, alternative
  renderers consuming the same plan JSON.

## Development setup

```bash
git clone https://github.com/Leo8718/cutonbeat.git
cd cutonbeat
pip install -r requirements.txt   # numpy only; librosa/faster-whisper optional
python3 -m unittest discover -s tests
python3 examples/make_demo.py     # synthetic end-to-end demo, needs ffmpeg
```

Requirements: Python 3.10+, `ffmpeg` and `ffprobe` on PATH.

## Pull requests

- One change per PR, with a test when the planner logic changes.
- Keep dependencies light: the core must run with numpy + FFmpeg only.
  Anything heavier goes behind a lazy import, like librosa and
  faster-whisper already do.
- Match the existing style: plain functions, docstrings that say *why*,
  no framework.
- Update `CHANGELOG.md` under an "Unreleased" heading.

## What not to send

- Generated media, model weights, or vendored binaries.
- Changes that merge planning into rendering (or the reverse) — the
  JSON plan between them is the whole point.
