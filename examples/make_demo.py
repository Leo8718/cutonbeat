#!/usr/bin/env python3
"""End-to-end CutOnBeat demo with fully synthetic media.

Generates three test clips and a 120 BPM click track with FFmpeg, asks
the planner for a 12-second beat-snapped edit plan, renders it, and
prints the render + QC report. No input files needed.

Usage:  python3 examples/make_demo.py [output-dir]
Requires: ffmpeg/ffprobe on PATH, numpy.
"""
import json, os, subprocess, sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from cutonbeat.edit_planner import build_edit_plan, detect_beats
from cutonbeat.renderer import render_plan


def sh(cmd):
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def main(out_dir="demo-output"):
    os.makedirs(out_dir, exist_ok=True)
    clips = []
    for name, color in [("clip-a", "0x224466"), ("clip-b", "0x446622"),
                        ("clip-c", "0x664422")]:
        path = os.path.join(out_dir, f"{name}.mp4")
        sh(["ffmpeg", "-y", "-f", "lavfi",
            "-i", f"color=c={color}:s=720x1280:r=30:d=8",
            "-vf", "drawtext=text='%{n}':fontsize=120:fontcolor=white:"
                   "x=(w-text_w)/2:y=(h-text_h)/2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", path])
        clips.append({"source": path, "label": name})

    music = os.path.join(out_dir, "music.wav")
    # 120 BPM click track: short 880 Hz bursts every 0.5 s for 12 s
    sh(["ffmpeg", "-y", "-f", "lavfi",
        "-i", "aevalsrc='sin(2*PI*880*t)*lt(mod(t,0.5),0.05)':s=22050:d=12",
        music])

    beats = detect_beats(music)
    print(f"detected {beats['bpm']} BPM via {beats['method']}, "
          f"{len(beats['beats'])} beats")

    plan = build_edit_plan(
        12.0, clips, music_path=music, transition="crossfade",
        subtitles=[{"start": 0.5, "end": 3.0, "text": "CutOnBeat demo"}])
    plan_path = os.path.join(out_dir, "plan.json")
    with open(plan_path, "w", encoding="utf-8") as f:
        json.dump(plan, f, indent=2)
    for s in plan["segments"]:
        print(f"segment {s['index']} {s['label']}: "
              f"{s['timeline_start']}-{s['timeline_end']}s "
              f"snapped_to_beat={s['snapped_to_beat']}")

    out = os.path.join(out_dir, "demo.mp4")
    report = render_plan(plan_path, out, width=720, height=1280, fps=30)
    print(json.dumps(report, indent=2))
    print(f"demo rendered: {out}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "demo-output")
