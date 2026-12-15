#!/usr/bin/env python3
"""CutOnBeat renderer -- the rendering layer.

Executes an edit-plan JSON (see edit_planner.py, schema v1) with FFmpeg:
trims and normalises segments, joins them with cut/crossfade transitions
that keep boundaries on the beat, lays a music bed with optional
sidechain-ducked voiceover, and burns subtitle slots.

Also provides three standalone helpers learned from real edit failures:
1. Blur-band guard: refuse blur bands that would cover too much of the
   frame or slice through the subject zone -- reject the edit instead of
   silently producing a clear-soft-clear sandwich.
2. Smooth Ken Burns: supersample 4x before zoompan so every frame moves
   a small step instead of panning in visible steps.
3. Frame-diff QC: median per-frame difference + frozen-frame ratio, so
   stepwise/still segments are caught numerically, not by eye.
"""
import argparse, json, os, statistics, subprocess, sys, tempfile

W, H, FPS = 1080, 1920, 30
MAX_BLUR_FRACTION = 0.35          # total blurred height / frame height
SUBJECT_ZONE = (0.30, 0.70)       # middle band that must stay clear


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"ffmpeg failed:\n{r.stderr[-2000:]}")
    return r


def check_blur_bands(bands, height=H):
    """bands: list of (y0, y1) in output pixels. Returns list of problems."""
    problems = []
    total = sum(y1 - y0 for y0, y1 in bands)
    if total / height > MAX_BLUR_FRACTION:
        problems.append(
            f"blur covers {total/height:.0%} of frame height "
            f"(limit {MAX_BLUR_FRACTION:.0%}): hiding this much of the "
            f"frame and keeping the subject clear are mutually exclusive "
            f"-- crop the area out or use cleaner footage instead")
    for y0, y1 in bands:
        lo, hi = SUBJECT_ZONE[0] * height, SUBJECT_ZONE[1] * height
        if y0 < hi and y1 > lo and (y1 - y0) > 0.12 * height:
            problems.append(
                f"band {y0}-{y1} cuts through the subject zone "
                f"({lo:.0f}-{hi:.0f}) with height {y1-y0}px: this creates "
                f"a clear-soft-clear sandwich; narrow it to the subtitle "
                f"line or cut the segment")
    return problems


def kenburns(image, out, seconds=6.0, zoom_to=1.12):
    frames = int(seconds * FPS)
    step = (zoom_to - 1.0) / frames
    vf = (f"scale={W*4}:{H*4}:force_original_aspect_ratio=increase,"
          f"crop={W*4}:{H*4},"
          f"zoompan=z='1+{step:.6f}*on':x='iw/2-(iw/zoom/2)':"
          f"y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS}")
    run(["ffmpeg", "-y", "-i", image, "-vf", vf, "-frames:v", str(frames),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", str(FPS), out])


def blur_bands(video, out, bands, feather=40):
    """Blur each (y0, y1) band with feathered top/bottom edges.

    The blurred patch is cropped `feather` px beyond the band on each
    side (clamped to the frame) and given an alpha gradient across that
    margin, so it melts into the clear picture instead of ending in the
    hard clear-soft-clear sandwich edge. feather=0
    restores the old hard edge."""
    problems = check_blur_bands(bands)
    if problems:
        sys.exit("REFUSED:\n- " + "\n- ".join(problems))
    # split -> blur whole frame -> crop each band from blurred copy -> overlay
    parts = [f"[0:v]split={len(bands)+1}[base]" +
             "".join(f"[b{i}]" for i in range(len(bands)))]
    cur = "base"
    for i, (y0, y1) in enumerate(bands):
        top = min(feather, y0)
        bot = min(feather, H - y1)
        cy0, cy1 = y0 - top, y1 + bot
        chain = (f"[b{i}]gblur=sigma=60,eq=brightness=-0.25,"
                 f"crop={W}:{cy1-cy0}:0:{cy0}")
        if top or bot:
            top_expr = f"Y/{top}" if top else "1"
            bot_expr = f"(H-1-Y)/{bot}" if bot else "1"
            chain += (f",format=yuva420p,geq=lum='lum(X,Y)':cb='cb(X,Y)'"
                      f":cr='cr(X,Y)':a='255*clip(min({top_expr},"
                      f"{bot_expr}),0,1)'")
        parts.append(chain + f"[band{i}]")
        nxt = f"v{i}"
        parts.append(f"[{cur}][band{i}]overlay=0:{cy0}[{nxt}]")
        cur = nxt
    parts.append(f"[{cur}]format=yuv420p[vout]")
    run(["ffmpeg", "-y", "-i", video, "-filter_complex", ";".join(parts),
         "-map", "[vout]", "-map", "0:a?", "-c:a", "copy",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", out])


def qc(video):
    """Median per-frame diff (0-255) on 270x480 gray frames + frozen ratio.

    Sampled at 12 fps: measuring at native fps false-alarms after frame
    rate conversion (24->30 fps duplicates ~20% of frames, which read as
    frozen). At 12 fps a truly still/stepwise segment still shows up,
    duplicated conversion frames do not."""
    w, h = 270, 480
    p = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", video,
         "-vf", f"fps=12,scale={w}:{h},format=gray", "-f", "rawvideo", "-"],
        capture_output=True)
    size = w * h
    frames = [p.stdout[i:i+size] for i in range(0, len(p.stdout) - size + 1, size)]
    if len(frames) < 2:
        sys.exit("QC: fewer than 2 frames decoded")
    diffs = []
    for a, b in zip(frames, frames[1:]):
        diffs.append(sum(abs(x - y) for x, y in zip(a[::37], b[::37]))
                     / len(a[::37]))
    frozen = sum(1 for d in diffs if d < 0.05) / len(diffs)
    med = statistics.median(diffs)
    verdict = "PASS"
    if frozen > 0.20:
        verdict = "FAIL: >20% frozen frames (stepwise/still segment)"
    return {"frames": len(frames), "median_frame_diff": round(med, 3),
            "frozen_ratio": round(frozen, 3), "verdict": verdict}


def _probe_duration(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", path], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"ffprobe failed for {path}: {r.stderr[-500:]}")
    return float(r.stdout.strip())


def _srt_time(t):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def render_plan(plan_path, out, width=W, height=H, fps=FPS):
    """Execute an edit-plan JSON (edit_planner.py schema v1).

    Trims each segment to its timeline slot, normalises to width x height,
    joins with the planned cut/crossfade transitions, lays the plan's
    music track under it (faded out at the end) and burns subtitle_slots
    if present. Crossfades extend the outgoing segment into its source
    material by the transition duration so the total stays on
    target_duration and boundaries stay where the planner put them
    (on the beat); if a source has no spare material the transition
    falls back to a hard cut and is reported, never silently shortened.
    Source-clip audio is not carried: the plan's music is the audio bed.
    Optional voiceover_slots ([{"start": s, "source": file}, ...], e.g.
    pre-generated TTS lines) are laid over the music at their start
    times with the music sidechain-ducked under the voice, so narration
    stays intelligible without hand-mixing. Returns a report dict.
    """
    with open(plan_path, encoding="utf-8") as f:
        plan = json.load(f)
    if plan.get("plan_version") != 1:
        sys.exit(f"unsupported plan_version: {plan.get('plan_version')!r}")
    segs = plan["segments"]
    if not segs:
        sys.exit("plan has no segments")
    target = float(plan["target_duration"])
    transitions = {round(t["at"], 3): t for t in plan.get("transitions", [])}

    # validate before rendering anything
    cursor, problems = 0.0, []
    for s in segs:
        if abs(s["timeline_start"] - cursor) > 0.05:
            problems.append(f"segment {s['index']}: timeline gap/overlap "
                            f"at {s['timeline_start']} (expected {cursor:.3f})")
        slot = s["timeline_end"] - s["timeline_start"]
        src_len = s["source_out"] - s["source_in"]
        if abs(slot - src_len) > 0.05:
            problems.append(f"segment {s['index']}: source length "
                            f"{src_len:.3f}s != timeline slot {slot:.3f}s")
        if not os.path.exists(s["source"]):
            problems.append(f"segment {s['index']}: source missing: {s['source']}")
        cursor = s["timeline_end"]
    if abs(cursor - target) > 0.05:
        problems.append(f"segments end at {cursor:.3f}s, target is {target}s")
    music = (plan.get("music") or {}).get("source")
    if music and not os.path.exists(music):
        problems.append(f"music source missing: {music}")
    voice_slots = plan.get("voiceover_slots") or []
    for n, vs in enumerate(voice_slots):
        if not os.path.exists(vs.get("source", "")):
            problems.append(f"voiceover {n}: source missing: {vs.get('source')}")
        if not 0 <= float(vs.get("start", -1)) < target:
            problems.append(f"voiceover {n}: start {vs.get('start')} "
                            f"outside 0-{target}s timeline")
    if problems:
        sys.exit("PLAN REFUSED:\n- " + "\n- ".join(problems))

    # decide each boundary: crossfade only if outgoing source can extend
    joins, notes = [], []
    for s in segs[:-1]:
        t = transitions.get(round(s["timeline_end"], 3),
                            {"type": "cut", "duration": 0.0})
        dur = float(t.get("duration") or 0.0)
        if t.get("type") == "crossfade" and dur > 0:
            spare = _probe_duration(s["source"]) - s["source_out"]
            if spare >= dur:
                joins.append(("crossfade", dur))
                continue
            notes.append(f"boundary {s['timeline_end']}s: crossfade fell "
                         f"back to cut (source has only {spare:.2f}s spare)")
        joins.append(("cut", 0.0))

    inputs, parts = [], []
    for i, s in enumerate(segs):
        inputs += ["-i", s["source"]]
        extra = joins[i][1] if i < len(joins) else 0.0
        length = (s["timeline_end"] - s["timeline_start"]) + extra
        parts.append(
            f"[{i}:v]trim=start={s['source_in']}:duration={length:.3f},"
            f"setpts=PTS-STARTPTS,fps={fps},"
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,format=yuv420p[v{i}]")
    cur, cur_len = "v0", segs[0]["timeline_end"] - segs[0]["timeline_start"] \
        + (joins[0][1] if joins else 0.0)
    for i, (kind, dur) in enumerate(joins, start=1):
        slot = segs[i]["timeline_end"] - segs[i]["timeline_start"]
        nxt_len = slot + (joins[i][1] if i < len(joins) else 0.0)
        if kind == "crossfade":
            offset = cur_len - dur
            parts.append(f"[{cur}][v{i}]xfade=transition=fade:"
                         f"duration={dur}:offset={offset:.3f}[x{i}]")
            cur_len = cur_len + nxt_len - dur
        else:
            parts.append(f"[{cur}][v{i}]concat=n=2:v=1:a=0[x{i}]")
            cur_len = cur_len + nxt_len
        cur = f"x{i}"

    slots = plan.get("subtitle_slots") or []
    tmp_srt = None
    if slots:
        fd, tmp_srt = tempfile.mkstemp(suffix=".srt")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for n, sl in enumerate(slots, 1):
                f.write(f"{n}\n{_srt_time(sl['start'])} --> "
                        f"{_srt_time(sl['end'])}\n{sl['text']}\n\n")
        esc = tmp_srt.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        style = ("FontName=Noto Sans CJK SC,FontSize=18,Bold=1,"
                 "PrimaryColour=&HFFFFFF,OutlineColour=&H80000000,"
                 "BorderStyle=1,Outline=2,MarginV=48,Alignment=2")
        parts.append(f"[{cur}]subtitles='{esc}':force_style='{style}'[vout]")
        cur = "vout"

    cmd = ["ffmpeg", "-y"] + inputs
    next_input = len(segs)
    if music:
        cmd += ["-i", music]
        fade_start = max(target - 1.5, 0.0)
        parts.append(f"[{next_input}:a]atrim=0:{target},"
                     f"asetpts=PTS-STARTPTS,"
                     f"afade=t=out:st={fade_start}:d=1.5[mus]")
        next_input += 1
    if voice_slots:
        vlabels = []
        for n, vs in enumerate(voice_slots):
            start = float(vs["start"])
            room = target - start
            if _probe_duration(vs["source"]) > room + 0.05:
                notes.append(f"voiceover {n} at {start}s runs past the "
                             f"{target}s end and was trimmed")
            cmd += ["-i", vs["source"]]
            delay_ms = int(round(start * 1000))
            parts.append(
                f"[{next_input}:a]atrim=0:{room:.3f},asetpts=PTS-STARTPTS,"
                f"aresample=48000,adelay={delay_ms}|{delay_ms},"
                f"apad,atrim=0:{target}[vo{n}]")
            vlabels.append(f"[vo{n}]")
            next_input += 1
        if len(vlabels) == 1:
            parts.append(f"{vlabels[0]}anull[vmix]")
        else:
            parts.append("".join(vlabels) +
                         f"amix=inputs={len(vlabels)}:normalize=0[vmix]")
    if music and voice_slots:
        # duck the music under the voice instead of burying the narration
        parts.append("[vmix]asplit=2[vmain][vside]")
        parts.append("[mus][vside]sidechaincompress=threshold=0.02:"
                     "ratio=8:attack=20:release=300[ducked]")
        parts.append("[ducked][vmain]amix=inputs=2:normalize=0,"
                     "alimiter=limit=0.95[aout]")
    elif music:
        parts.append("[mus]anull[aout]")
    elif voice_slots:
        parts.append("[vmix]alimiter=limit=0.95[aout]")
    cmd += ["-filter_complex", ";".join(parts), "-map", f"[{cur}]"]
    if music or voice_slots:
        cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "160k"]
    cmd += ["-t", str(target), "-r", str(fps), "-c:v", "libx264",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", out]
    try:
        run(cmd)
    finally:
        if tmp_srt:
            os.unlink(tmp_srt)
    report = {"out": out, "target_duration": target,
              "actual_duration": round(_probe_duration(out), 3),
              "size": f"{width}x{height}", "fps": fps,
              "segments": len(segs),
              "joins": [f"{k}@{segs[i]['timeline_end']}s"
                        for i, (k, _) in enumerate(joins)],
              "subtitle_slots": len(slots),
              "voiceover_slots": len(voice_slots), "notes": notes}
    report["qc"] = qc(out)
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("kenburns"); k.add_argument("image"); k.add_argument("out")
    k.add_argument("--seconds", type=float, default=6.0)
    b = sub.add_parser("blur"); b.add_argument("video"); b.add_argument("out")
    b.add_argument("--band", action="append", required=True,
                   help="y0-y1 in 1080x1920 pixels, repeatable")
    b.add_argument("--feather", type=int, default=40,
                   help="edge feather in px (0 = hard edge)")
    q = sub.add_parser("qc"); q.add_argument("video")
    r = sub.add_parser("render-plan"); r.add_argument("plan"); r.add_argument("out")
    r.add_argument("--width", type=int, default=W)
    r.add_argument("--height", type=int, default=H)
    r.add_argument("--fps", type=int, default=FPS)
    a = ap.parse_args()
    if a.cmd == "kenburns":
        kenburns(a.image, a.out, a.seconds); print(json.dumps(qc(a.out)))
    elif a.cmd == "blur":
        bands = [tuple(int(x) for x in s.split("-")) for s in a.band]
        blur_bands(a.video, a.out, bands, a.feather); print("blurred:", a.out)
    elif a.cmd == "render-plan":
        print(json.dumps(render_plan(a.plan, a.out, a.width, a.height, a.fps),
                         ensure_ascii=False))
    else:
        print(json.dumps(qc(a.video), ensure_ascii=False))
