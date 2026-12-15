#!/usr/bin/env python3
"""CutOnBeat edit planner -- the planning layer.

The rendering layer (renderer.py) knows HOW to cut; this
module decides WHERE to cut. It analyses music beats, video scene cuts and
speech timestamps, then emits an edit-plan JSON that a renderer (FFmpeg
script, Concat MCP, Remotion template) can execute. Planning and rendering
stay separate so the same plan can be re-rendered with a richer template
without re-deciding the edit.

Edit-plan JSON schema (version 1)
---------------------------------
{
  "plan_version": 1,
  "target_duration": 45.0,                // seconds, total timeline length
  "music": {                              // null if no music track
    "source": "track.mp3",
    "bpm": 112.3,
    "beats": [0.51, 1.05, ...]            // beat timestamps in music time;
                                          // music is assumed to start at
                                          // timeline 0
  },
  "segments": [                           // in timeline order, contiguous
    {
      "index": 0,
      "source": "clip-a.mp4",
      "label": "entrance",                // optional, may be null
      "source_in": 0.0,                   // in-point inside source clip
      "source_out": 6.02,                 // out-point inside source clip
      "timeline_start": 0.0,              // where it lands on the timeline
      "timeline_end": 6.02,
      "snapped_to_beat": 6.02             // beat the end boundary snapped
                                          // to, or null if not snapped
    }
  ],
  "transitions": [                        // one per segment boundary
    {"at": 6.02, "type": "cut", "duration": 0.0},
    {"at": 18.1, "type": "crossfade", "duration": 0.3}
  ],
  "subtitle_slots": [                     // may be empty
    {"start": 1.2, "end": 3.4, "text": "..."}
  ],
  "voiceover_slots": [                    // may be empty; pre-generated
    {"start": 1.2, "source": "line1.mp3"} // TTS/narration lines, music
  ]                                       // is ducked under them
}

Segment boundaries are snapped to the nearest music beat (within a
tolerance) so cuts land on the rhythm instead of mid-bar -- the main
reason raw FFmpeg splices look cheap.

Dependencies: ffmpeg/ffprobe on PATH (scene detection, probing).
librosa (beat detection) and faster-whisper (transcription) are optional
and imported lazily; without librosa a documented numpy fallback is used
for beats, and transcription raises a clear error instead of faking it.
"""
import argparse, json, math, re, subprocess, sys

PLAN_VERSION = 1
SNAP_TOLERANCE = 1.5          # max seconds a boundary may move to hit a beat
MIN_SEGMENT = 1.0             # never emit a segment shorter than this


# ---------------------------------------------------------------- probing
def probe_duration(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", path], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {r.stderr[-500:]}")
    return float(r.stdout.strip())


# ------------------------------------------------------------ beat tracking
def detect_beats(audio_path):
    """Return {"bpm": float, "beats": [seconds...], "method": str}."""
    try:
        import librosa
    except ImportError:
        return _detect_beats_fallback(audio_path)
    y, sr = librosa.load(audio_path, sr=22050, mono=True)
    onset_env = librosa.onset.onset_strength(y=y, sr=sr)
    tempo, beat_frames = librosa.beat.beat_track(
        onset_envelope=onset_env, sr=sr, units="frames")
    bpm = float(tempo[0]) if hasattr(tempo, "__len__") else float(tempo)
    beats = [round(float(t), 3)
             for t in librosa.frames_to_time(beat_frames, sr=sr)]
    return {"bpm": round(bpm, 1), "beats": beats, "method": "librosa"}


def _detect_beats_fallback(audio_path):
    """Fallback when librosa is unavailable: decode to PCM with ffmpeg,
    build a simple onset-energy envelope with numpy, estimate tempo by
    autocorrelation (40-200 BPM), then place a regular beat grid anchored
    on the strongest onset. Cruder than librosa (no dynamic programming,
    assumes steady tempo) but keeps the planner usable anywhere."""
    import numpy as np
    sr = 22050
    p = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", audio_path, "-ac", "1",
         "-ar", str(sr), "-f", "f32le", "-"], capture_output=True)
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError(f"ffmpeg could not decode {audio_path}")
    y = np.frombuffer(p.stdout, dtype=np.float32)
    hop = 512
    frames = len(y) // hop
    energy = np.sqrt(np.mean(
        y[:frames * hop].reshape(frames, hop) ** 2, axis=1) + 1e-12)
    onset = np.maximum(np.diff(energy, prepend=energy[0]), 0)
    onset = onset - onset.mean()
    fps = sr / hop
    corr = np.correlate(onset, onset, mode="full")[len(onset) - 1:]
    lo, hi = int(fps * 60 / 200), int(fps * 60 / 40)
    lag = lo + int(np.argmax(corr[lo:hi]))
    period = lag / fps
    bpm = 60.0 / period
    anchor = int(np.argmax(onset)) / fps
    duration = len(y) / sr
    beats, t = [], anchor % period
    while t < duration:
        beats.append(round(float(t), 3))
        t += period
    return {"bpm": round(float(bpm), 1), "beats": beats,
            "method": "fallback-numpy-autocorrelation"}


# ----------------------------------------------------------- scene detection
def detect_scenes(video_path, threshold=0.3):
    """Return [{"time": seconds, "score": scene_score}, ...] for cuts whose
    ffmpeg scene-change score exceeds threshold (0-1; lower = more
    sensitive). Default 0.3: on test footage with similar scenes and
    soft joins, true cuts scored 0.28-0.42, so the textbook 0.4 missed
    half of them; drop to 0.2 for very similar scenes, raise toward 0.5
    for hard cuts between unlike shots."""
    r = subprocess.run(
        ["ffmpeg", "-v", "info", "-i", video_path,
         "-vf", f"select='gt(scene,{threshold})',metadata=print:file=-",
         "-an", "-f", "null", "-"], capture_output=True, text=True)
    cuts, pending_time = [], None
    for line in r.stdout.splitlines():
        m = re.search(r"pts_time:([0-9.]+)", line)
        if m:
            pending_time = float(m.group(1))
        m = re.search(r"lavfi\.scene_score=([0-9.]+)", line)
        if m and pending_time is not None:
            cuts.append({"time": round(pending_time, 3),
                         "score": round(float(m.group(1)), 3)})
            pending_time = None
    return cuts


# -------------------------------------------------------------- transcription
def transcribe(audio_path, model_size="tiny", language=None):
    """Speech transcription with word-level timestamps via faster-whisper
    (CPU, int8). Returns {"language": str, "segments": [{start, end, text,
    words: [{start, end, word}]}]}. Raises RuntimeError if faster-whisper
    is not installed -- callers must not treat that as 'no speech'."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise RuntimeError(
            "faster-whisper is not installed; transcription unavailable "
            "(pip install faster-whisper)") from e
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    # Decode with ffmpeg and hand faster-whisper a numpy array: its own
    # decoder goes through PyAV, whose API broke across versions
    # (metadata_errors removed in av>=16 vs faster-whisper 1.2.1).
    import numpy as np
    p = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", audio_path, "-ac", "1",
         "-ar", "16000", "-f", "f32le", "-"], capture_output=True)
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError(f"ffmpeg could not decode {audio_path}")
    audio = np.frombuffer(p.stdout, dtype=np.float32)
    segments, info = model.transcribe(
        audio, language=language, word_timestamps=True)
    out = []
    for seg in segments:
        out.append({
            "start": round(seg.start, 3), "end": round(seg.end, 3),
            "text": seg.text.strip(),
            "words": [{"start": round(w.start, 3), "end": round(w.end, 3),
                       "word": w.word} for w in (seg.words or [])],
        })
    return {"language": info.language, "segments": out}


# --------------------------------------------------------------- plan builder
def _snap(t, beats, tolerance=SNAP_TOLERANCE):
    """Nearest beat to t within tolerance, else None."""
    if not beats:
        return None
    nearest = min(beats, key=lambda b: abs(b - t))
    return nearest if abs(nearest - t) <= tolerance else None


def build_edit_plan(target_duration, clips, music_path=None, beats=None,
                    bpm=None, subtitles=None, transition="cut",
                    transition_duration=0.3, voiceover=None):
    """Build an edit plan (schema in module header).

    clips: list of dicts {"source": path, "duration": seconds (optional,
    probed if missing), "in": in-point (default 0), "label": optional}.
    The target duration is split evenly across clips; a clip shorter than
    its slot contributes its full length and the leftover is redistributed
    to the remaining clips. Internal boundaries snap to the nearest music
    beat within SNAP_TOLERANCE. Music is assumed to start at timeline 0;
    pass beats/bpm directly or let them be detected from music_path.
    subtitles: optional list of {"start","end","text"} for subtitle_slots.
    voiceover: optional list of {"start","source"} for voiceover_slots
    (pre-generated TTS/narration audio; renderer ducks music under it).
    """
    if not clips:
        raise ValueError("at least one clip is required")
    if target_duration <= 0:
        raise ValueError("target_duration must be positive")
    if music_path and beats is None:
        detected = detect_beats(music_path)
        beats, bpm = detected["beats"], detected["bpm"]
    beats = beats or []

    norm = []
    for c in clips:
        dur = c.get("duration") or probe_duration(c["source"])
        start_in = float(c.get("in", 0.0))
        norm.append({"source": c["source"], "label": c.get("label"),
                     "in": start_in, "available": max(dur - start_in, 0.0)})

    total_available = sum(c["available"] for c in norm)
    if total_available + 1e-6 < target_duration:
        raise ValueError(
            f"clips provide {total_available:.2f}s of material, "
            f"less than the {float(target_duration):.2f}s target; "
            "add clips or shorten the target")

    # even split with redistribution when a clip is too short for its slot
    slots = [None] * len(norm)
    remaining, pending = float(target_duration), list(range(len(norm)))
    while pending:
        share = remaining / len(pending)
        short = [i for i in pending if norm[i]["available"] < share]
        if not short:
            for i in pending:
                slots[i] = share
            break
        for i in short:
            slots[i] = norm[i]["available"]
            remaining -= slots[i]
            pending.remove(i)

    segments, transitions, cursor = [], [], 0.0
    for i, (clip, slot) in enumerate(zip(norm, slots)):
        end = cursor + slot
        snapped = None
        if i < len(norm) - 1:               # internal boundary: snap it
            snapped = _snap(end, beats)
            if snapped is not None and snapped - cursor >= MIN_SEGMENT:
                # keep the next clip able to absorb the shift, and never
                # extend this segment past the source material available
                shift = snapped - end
                if (slots[i + 1] - shift >= MIN_SEGMENT
                        and snapped - cursor <= clip["available"] + 1e-6):
                    slots[i + 1] -= shift
                    end = snapped
                else:
                    snapped = None
            else:
                snapped = None
        else:
            end = float(target_duration)    # last segment ends on target
        segments.append({
            "index": i, "source": clip["source"], "label": clip["label"],
            "source_in": round(clip["in"], 3),
            "source_out": round(clip["in"] + (end - cursor), 3),
            "timeline_start": round(cursor, 3),
            "timeline_end": round(end, 3),
            "snapped_to_beat": snapped,
        })
        if i < len(norm) - 1:
            transitions.append({
                "at": round(end, 3), "type": transition,
                "duration": transition_duration if transition != "cut" else 0.0,
            })
        cursor = end

    return {
        "plan_version": PLAN_VERSION,
        "target_duration": float(target_duration),
        "music": ({"source": music_path, "bpm": bpm, "beats": beats}
                  if music_path or beats else None),
        "segments": segments,
        "transitions": transitions,
        "subtitle_slots": subtitles or [],
        "voiceover_slots": voiceover or [],
    }


# ------------------------------------------------------------------------ CLI
if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("beats"); b.add_argument("audio")
    s = sub.add_parser("scenes"); s.add_argument("video")
    s.add_argument("--threshold", type=float, default=0.3)
    t = sub.add_parser("transcribe"); t.add_argument("audio")
    t.add_argument("--model", default="tiny")
    t.add_argument("--language", default=None)
    p = sub.add_parser("plan")
    p.add_argument("--target", type=float, required=True)
    p.add_argument("--music", default=None)
    p.add_argument("--clip", action="append", required=True,
                   help="source clip path, repeatable; order = timeline order")
    p.add_argument("--transition", default="cut",
                   choices=["cut", "crossfade"])
    p.add_argument("--out", default=None, help="write plan JSON here")
    a = ap.parse_args()

    if a.cmd == "beats":
        print(json.dumps(detect_beats(a.audio), ensure_ascii=False))
    elif a.cmd == "scenes":
        print(json.dumps(detect_scenes(a.video, a.threshold),
                         ensure_ascii=False))
    elif a.cmd == "transcribe":
        print(json.dumps(transcribe(a.audio, a.model, a.language),
                         ensure_ascii=False))
    else:
        plan = build_edit_plan(
            a.target, [{"source": c} for c in a.clip],
            music_path=a.music, transition=a.transition)
        text = json.dumps(plan, ensure_ascii=False, indent=2)
        if a.out:
            with open(a.out, "w", encoding="utf-8") as f:
                f.write(text + "\n")
            print(f"plan written: {a.out} "
                  f"({len(plan['segments'])} segments, "
                  f"{plan['target_duration']}s)")
        else:
            print(text)
