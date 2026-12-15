# Changelog

All notable changes to CutOnBeat are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/).

## [0.1.1] - 2026-12-15

### Fixed
- `build_edit_plan` now refuses a target duration longer than the total
  material the clips provide, instead of emitting a final segment that
  runs past the end of its source clip. The error states how much
  material is available and how much was requested.
- `build_edit_plan` now rejects a non-positive `target_duration`.

### Added
- Unit tests for the planner (`tests/test_edit_planner.py`): beat
  snapping, slot redistribution when a clip is short, contiguous
  timeline invariants, and the validation above. They run with the
  standard library only — no media files, no FFmpeg:
  `python3 -m unittest discover -s tests`
- `CONTRIBUTING.md` and this changelog.
- `.gitignore` (media files, virtualenvs, demo output).

## [0.1.0] - 2026-12-15

### Added
- Edit planner: beat detection (librosa, with a numpy autocorrelation
  fallback), FFmpeg scene detection, optional faster-whisper
  transcription with word timestamps, and an edit-plan builder that
  snaps segment boundaries to the nearest music beat.
- Plan renderer: plan validation, cut/crossfade transitions that keep
  boundaries on the beat, subtitle slots, voiceover slots with
  sidechain music ducking, feathered blur bands with a subject-zone
  guard, smooth Ken Burns, and a frame-diff QC pass.
- End-to-end demo with synthetic media (`examples/make_demo.py`) and a
  sample edit plan (`examples/sample-edit-plan.json`).
