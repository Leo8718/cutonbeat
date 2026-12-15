"""CutOnBeat: plan short-video edits on the beat, render them with FFmpeg.

Two layers, deliberately separate:
- cutonbeat.edit_planner decides WHERE to cut (beats, scenes, speech)
  and emits an edit-plan JSON.
- cutonbeat.renderer decides HOW to cut and executes a plan.
"""

__version__ = "0.1.0"
