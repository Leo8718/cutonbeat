"""Unit tests for the CutOnBeat edit planner.

Standard library only: clips carry explicit durations, so nothing here
needs media files or FFmpeg. Run from the repo root:

    python3 -m unittest discover -s tests
"""
import unittest

from cutonbeat.edit_planner import _snap, build_edit_plan


def clips(*durations):
    return [{"source": f"clip{i}.mp4", "duration": d}
            for i, d in enumerate(durations)]


class SnapTests(unittest.TestCase):
    def test_snaps_to_nearest_beat_within_tolerance(self):
        self.assertEqual(_snap(6.2, [5.0, 6.0, 7.0]), 6.0)

    def test_no_snap_beyond_tolerance(self):
        self.assertIsNone(_snap(10.0, [5.0, 6.0]))

    def test_no_beats_no_snap(self):
        self.assertIsNone(_snap(6.0, []))


class BuildEditPlanTests(unittest.TestCase):
    def test_boundaries_snap_to_beats(self):
        plan = build_edit_plan(12.0, clips(20, 20), beats=[6.4], bpm=94.0)
        first, second = plan["segments"]
        self.assertEqual(first["timeline_end"], 6.4)
        self.assertEqual(first["snapped_to_beat"], 6.4)
        self.assertEqual(second["timeline_start"], 6.4)
        self.assertEqual(second["timeline_end"], 12.0)

    def test_timeline_is_contiguous_and_ends_on_target(self):
        plan = build_edit_plan(30.0, clips(20, 20, 20),
                               beats=[9.8, 20.3], bpm=100.0)
        segments = plan["segments"]
        self.assertEqual(segments[0]["timeline_start"], 0.0)
        for prev, nxt in zip(segments, segments[1:]):
            self.assertEqual(prev["timeline_end"], nxt["timeline_start"])
        self.assertEqual(segments[-1]["timeline_end"], 30.0)
        self.assertEqual(len(plan["transitions"]), len(segments) - 1)

    def test_short_clip_redistributes_leftover(self):
        # First clip only has 3s; the other two absorb the rest.
        plan = build_edit_plan(15.0, clips(3, 20, 20))
        lengths = [s["timeline_end"] - s["timeline_start"]
                   for s in plan["segments"]]
        self.assertEqual(lengths, [3.0, 6.0, 6.0])

    def test_segment_never_exceeds_source_material(self):
        plan = build_edit_plan(12.0, clips(6.1, 20), beats=[6.4], bpm=94.0)
        for seg in plan["segments"]:
            self.assertLessEqual(seg["source_out"], 20)
        # Snapping to 6.4 would overrun the 6.1s first clip, so no snap.
        self.assertIsNone(plan["segments"][0]["snapped_to_beat"])

    def test_in_point_counts_against_available_material(self):
        plan = build_edit_plan(
            8.0, [{"source": "a.mp4", "duration": 10, "in": 2.0},
                  {"source": "b.mp4", "duration": 10}])
        self.assertEqual(plan["segments"][0]["source_in"], 2.0)
        self.assertEqual(plan["segments"][0]["source_out"], 6.0)


class ValidationTests(unittest.TestCase):
    def test_no_clips_rejected(self):
        with self.assertRaises(ValueError):
            build_edit_plan(10.0, [])

    def test_non_positive_target_rejected(self):
        with self.assertRaises(ValueError):
            build_edit_plan(0.0, clips(20))

    def test_target_longer_than_material_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            build_edit_plan(45.0, clips(10, 10))
        self.assertIn("20.00s", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
